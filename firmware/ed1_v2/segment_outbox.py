"""ED2 的补传队列：最多 1000 条，分段存文件。只打进 ED2 的程序包。

整份重写 1000 条（约 400 KB）太慢。这里每段约 50 条、一个文件，格式和单文件队列相同：
新读数只重写最后一段，一轮读数攒在一起写一次；前面的段不再改，整段都有回执后删掉。
回执不单独写文件，断电最多让一段多发一次，平台按编号去重。
最后一段一直留着，下一个编号记在它里面。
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
        numbers = sorted(
            int(entry[len(prefix):]) for entry in os.listdir(folder)
            if entry.startswith(prefix) and entry[len(prefix):].isdigit()
        )
        stream_id = self.stream_id
        broken = []
        for number in numbers:
            try:
                state = self._read(self._segment_path(number))
            except OutboxError:
                # 坏了一段不能让盒子起不来：其余的照发，坏的挪开。
                # 坏的是最后一段时，用过的编号就不知道了，换一个新的编号前缀。
                broken.append(number)
                self.stream_id, self.next_sequence = stream_id, 0
                continue
            self.stream_id = state["stream_id"]
            self.next_sequence = state["next_sequence"]
            self.segments.append([number, state["items"]])
            self.items = self.items + state["items"]
        if not self.segments or self.segments[-1][0] != numbers[-1]:
            self.segments.append([numbers[-1] + 1 if numbers else 0, []])
        if broken:
            self.flush()  # 先记下新的编号前缀，再挪走坏的
            for number in broken:
                os.rename(self._segment_path(number), self.path + ".bad")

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
