"""实物检查脚本 firmware/ed2_checks/camera_1b_check.py 第 1 步（TF 卡）的提示。

不跑 main_check，只调卡那几个函数。
"""

import sys
import types
from pathlib import Path

from test_ed2_camera_upload_check import script as upload_script

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "firmware/ed2_checks/camera_1b_check.py").read_text(encoding="utf-8")


def load_check():
    module = types.ModuleType("ed2_card_check_test")
    body, call = SOURCE.rsplit("main_check()", 1)
    assert call.strip() == ""  # 文件最后一行是 main_check()：去掉它，只定义函数
    exec(compile(body, "camera_1b_check.py", "exec"), module.__dict__)  # noqa: S102
    return module


class Machine:
    """建 SDCard 一律报 -259：上次运行（正式程序或 F5 前）建的卡对象还占着主控。"""

    def __init__(self):
        self.made = []

    def SDCard(self, slot):  # noqa: N802 - 照 MicroPython 的名字
        self.made.append(slot)
        raise OSError(-259)


class Hw:
    SD_SLOT = 0
    SD_MOUNT = "/sd"

    def __init__(self, machine):
        self.machine = machine
        self.events = []

    def mount_card(self, machine, os_module):
        return "CARD_MISSING"

    def card_object(self, machine):
        return machine.SDCard(slot=self.SD_SLOT)

    def _drop_card(self):
        self.events.append(("drop", list(self.machine.made)))


def test_card_missing_hint_mentions_reset_after_formal_program(monkeypatch, capsys):
    check = load_check()
    machine = Machine()
    monkeypatch.setitem(sys.modules, "machine", machine)
    assert check.check_card(Hw(machine)) is False
    item, ok, text = check.RESULTS[-1]
    assert ok is False and "没检测到卡" in text and "装了正式程序的话，先按复位键再跑" in text



def test_other_slots_release_card_first_and_explain_259(capsys):
    check = load_check()
    machine = Machine()
    hw = Hw(machine)
    assert check.try_other_slots(machine, hw) is None
    assert hw.events == [("drop", [])]  # 先释放，再去建 slot 1
    assert machine.made == [1]
    assert "-259 可能只是主控被 slot 0 占着" in capsys.readouterr().out


def test_scripts_open_lan_on_old_and_new_program(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "firmware/ed1_v2"))
    wlan = object()
    old, new = type("Lan", (), {}), type("Lan", (), {"keep_default": None})
    for check in (load_check(), upload_script):
        assert check.lan_link(types.SimpleNamespace(Lan=old), wlan) is wlan
        link = check.lan_link(types.SimpleNamespace(Lan=new), wlan)
        assert link.kind == "WIFI" and link.iface is wlan
