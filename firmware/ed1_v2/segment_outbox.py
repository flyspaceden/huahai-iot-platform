"""ED2 的补传队列：最多 1000 条，分段存文件。只打进 ED2 的程序包。

整份重写 1000 条（约 400 KB）太慢。这里每段约 50 条、一个文件，格式和单文件队列相同：
新读数只重写最后一段，一轮读数攒在一起写一次；前面的段不再改，整段都有回执后删掉。
回执不单独写文件，断电最多让一段多发一次，平台按编号去重。
每次开机用新的随机编号前缀，从新的一段写起：编号不靠存储里剩下的东西，不会重。
以前的读数保留原来的编号。
"""

import os

from mqtt_outbox import Outbox, OutboxError

MAX_ITEMS = 1000
SEGMENT_ITEMS = 50


def _remove(path):
    try:  # noqa: SIM105 - MicroPython 没有 contextlib
        os.remove(path)
    except OSError:
        pass


class SegmentOutbox(Outbox):
    def __init__(self, path, node_id, limit=MAX_ITEMS, stream_id=None):
        self.segments = []  # [段号, 这一段还没有回执的读数]
        Outbox.__init__(self, path, node_id, limit, stream_id)

    def _segment_path(self, number):
        return self.path + "." + str(number)

    def _load(self):
        folder, name = self.path.rsplit("/", 1)
        prefix = name + "."
        numbers = set()
        for entry in os.listdir(folder):
            if entry.startswith(prefix):
                number = entry[len(prefix):]
                if number.endswith(".tmp"):
                    number = number[:-4]
                if number.isdigit():
                    numbers.add(int(number))
        numbers = sorted(numbers)
        for number in numbers:
            items = self._load_segment(self._segment_path(number))
            if items is not None:
                self.segments.append([number, items])
                self.items = self.items + items
        self.segments.append([numbers[-1] + 1 if numbers else 0, []])
        self._drop_finished()

    def _load_segment(self, path):
        """读一段。坏了、读不出都不能让盒子起不来：挪开，接着读别的段。"""
        temporary = path + ".tmp"
        state = self._try_read(path)
        if state is None:
            # 改名时断电，旧文件可能已经没了，内容都在临时文件里。
            state = self._try_read(temporary)
            if state is not None:
                try:  # noqa: SIM105 - MicroPython 没有 contextlib
                    os.rename(temporary, path)
                except OSError:
                    pass  # 下次开机再改名
                return state["items"]
        _remove(temporary)
        return None if state is None else state["items"]

    def _try_read(self, path):
        try:
            return self._read(path)
        except (OutboxError, OSError):
            if not path.endswith(".tmp"):
                _remove(self.path + ".bad")
                try:  # noqa: SIM105 - 挪不开就留着，下次开机再试
                    os.rename(path, self.path + ".bad")
                except OSError:
                    pass
            return None

    def _commit(self, items, next_sequence=None):
        """只改内存；新读数等 flush 写进文件后才发。"""
        if next_sequence is None:
            index = 0
            while index < len(items) and items[index] is self.items[index]:
                index += 1
            done = self.items[index]
            for segment in self.segments:
                segment[1] = [item for item in segment[1] if item is not done]
        else:
            if not self.failed and len(self.segments[-1][1]) >= SEGMENT_ITEMS:
                self.segments.append([self.segments[-1][0] + 1, []])
            self.segments[-1][1].append(items[-1])
            self.next_sequence = next_sequence
            self.failed = True
        self.items = items
        self._drop_finished()

    def flush(self):
        number, items = self.segments[-1]
        self._save(self._segment_path(number), items)
        self.failed = False
        self._drop_finished()

    def _drop_finished(self):
        if self.failed:
            return  # 新的一段还没写成，旧的先留着
        for segment in self.segments[:-1]:
            if not segment[1]:
                _remove(self._segment_path(segment[0]))
                self.segments.remove(segment)
